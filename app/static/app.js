import { Chess } from "./chess.min.js";
"use strict";

const tg = window.Telegram?.WebApp;
tg?.ready();
tg?.expand();

const initData = tg?.initData || "";
const $ = id => document.getElementById(id);

let game = new Chess();
let selected = null;
let room = null;
let mode = "local";
let flipped = false;
let ws = null;
let user = null;
let pollTimer = null;
let computerThinking = false;

const glyph = {
  k: "♚", q: "♛", r: "♜", b: "♝", n: "♞", p: "♟︎",
  K: "♔", Q: "♕", R: "♖", B: "♗", N: "♘", P: "♙"
};

async function request(path, method = "POST", body = {}) {
  const options = {
    method,
    headers: { "Content-Type": "application/json" }
  };

  if (method !== "GET") {
    options.body = JSON.stringify({ ...body, initData });
  }

  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));

  if (!response.ok) {
    throw new Error(data.detail || "Ошибка сервера");
  }

  return data;
}

function notify(message) {
  if (tg?.showAlert) {
    tg.showAlert(String(message));
  } else {
    alert(String(message));
  }
}

function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

function closeConnection() {
  stopPolling();

  if (ws) {
    ws.onclose = null;
    ws.close();
    ws = null;
  }
}

function showGame(title) {
  $("home").classList.add("hidden");
  $("game").classList.remove("hidden");
  $("gameTitle").textContent = title;
  render();
}

function showHome() {
  closeConnection();
  room = null;
  mode = "local";
  selected = null;

  $("game").classList.add("hidden");
  $("home").classList.remove("hidden");
}

function render() {
  const board = $("board");
  board.innerHTML = "";

  const rows = flipped
    ? [7, 6, 5, 4, 3, 2, 1, 0]
    : [0, 1, 2, 3, 4, 5, 6, 7];

  const cols = flipped
    ? [7, 6, 5, 4, 3, 2, 1, 0]
    : [0, 1, 2, 3, 4, 5, 6, 7];

  const history = game.history({ verbose: true });
  const lastMove = history.length
    ? history[history.length - 1]
    : null;

  const possible = selected
    ? game.moves({ square: selected, verbose: true })
    : [];

  rows.forEach(r => {
    cols.forEach(c => {
      const square = "abcdefgh"[c] + (8 - r);
      const piece = game.get(square);
      const element = document.createElement("div");

      element.className =
        "square " + ((r + c) % 2 ? "dark" : "light");

      element.dataset.square = square;

      if (selected === square) {
        element.classList.add("selected");
      }

      if (
        lastMove &&
        (lastMove.from === square || lastMove.to === square)
      ) {
        element.classList.add("last-move");
      }

      const destination = possible.find(move => move.to === square);

      if (destination) {
        element.classList.add(piece ? "capture" : "target");
      }

      if (piece) {
        const span = document.createElement("span");
        const key = piece.color === "w"
          ? piece.type.toUpperCase()
          : piece.type;

        span.textContent = glyph[key];
        span.className =
          piece.color === "w" ? "whitepiece" : "blackpiece";

        element.appendChild(span);
      }

      const displayedRank = flipped ? r + 1 : 8 - r;
      const displayedFile = "abcdefgh"[c];

      if (c === (flipped ? 7 : 0)) {
        const coordinate = document.createElement("small");
        coordinate.className = "coord";
        coordinate.textContent = displayedRank;
        element.appendChild(coordinate);
      }

      if (r === (flipped ? 0 : 7)) {
        const coordinate = document.createElement("small");
        coordinate.className = "file-coord";
        coordinate.textContent = displayedFile;
        element.appendChild(coordinate);
      }

      element.addEventListener("click", () => tap(square));
      board.appendChild(element);
    });
  });

  updateGameInfo();
}
function updateGameInfo() {
  let status;

  if (game.isCheckmate()) {
    status = "Мат! Победили " +
      (game.turn() === "w" ? "чёрные" : "белые");
  } else if (game.isDraw()) {
    status = "Ничья";
  } else {
    status = game.turn() === "w" ? "Ход белых" : "Ход чёрных";

    if (game.isCheck()) {
      status += " · Шах";
    }
  }

  if (game.isGameOver() && mode === "computer") {
    status += " · Партия завершена";
  }

  $("gameStatus").textContent = status;
  $("fen").textContent = "";

  $("moves").textContent = game.history().length
    ? game.history().join("  ")
    : "Пока нет ходов";

  $("player").textContent =
    mode === "online"
      ? (room?.yourColor === "white" ? "Вы · Белые" : "Вы · Чёрные")
      : "Вы · Белые";

  $("opponent").textContent =
    mode === "computer"
      ? "Компьютер · Stockfish"
      : mode === "online"
        ? room?.status === "waiting"
          ? "Ожидание соперника..."
          : "Соперник"
        : "Локальная партия";
}

function tap(square) {
  if (game.isGameOver() || computerThinking) return;

  if (mode === "computer" && game.turn() === "b") return;

  if (mode === "online" && room) {
    const myColor = room.yourColor === "white" ? "w" : "b";
    if (game.turn() !== myColor) return;
  }

  const piece = game.get(square);

  if (selected) {
    const possible = game.moves({
      square: selected,
      verbose: true
    }).filter(move => move.to === square);

    if (possible.length) {
      let promotion;

      if (possible.some(move => move.promotion)) {
        const answer = prompt(
          "Выбери превращение пешки: ферзь, ладья, слон или конь.\nВведи q, r, b или n.",
          "q"
        );

        promotion = (answer || "q").toLowerCase();

        if (!["q", "r", "b", "n"].includes(promotion)) {
          notify("Неверный выбор фигуры.");
          return;
        }
      }

      const move = game.move({
        from: selected,
        to: square,
        ...(promotion ? { promotion } : {})
      });

      selected = null;

      if (move) {
        afterMove();
        return;
      }
    }
  }

  selected =
    piece && piece.color === game.turn() ? square : null;

  render();
}

async function afterMove() {
  selected = null;
  render();

  if (game.isGameOver()) {
    if (mode === "online" && room) {
      notify("Партия завершена.");
    }
    return;
  }

  if (mode === "online" && room) {
    try {
      const history = game.history({ verbose: true });
      const last = history[history.length - 1];

      room = await request(
        `/api/rooms/${room.id}/move`,
        "POST",
        {
          uci: last.from + last.to + (last.promotion || "")
        }
      );

      syncRoom(room);

      if (ws?.readyState === WebSocket.OPEN) {
        ws.send("move");
      }
    } catch (error) {
      notify(error.message);
      await refreshRoom();
    }

    return;
  }

  if (mode === "computer" && !game.isGameOver()) {
    computerMove();
  }
}

async function computerMove() {
  if (computerThinking || game.isGameOver()) return;

  computerThinking = true;
  $("gameStatus").textContent = "Компьютер думает...";

  try {
    const data = await request(
      "/api/engine/move",
      "POST",
      { uci: game.fen() }
    );

    const move = game.move({
      from: data.uci.slice(0, 2),
      to: data.uci.slice(2, 4),
      promotion: data.uci[4] || "q"
    });

    if (!move) {
      throw new Error("Компьютер вернул недопустимый ход.");
    }

    if (data.engine === "fallback") {
      $("connection").textContent = "● Упрощённый режим";
    }

    render();
  } catch (error) {
    notify("Ошибка компьютера: " + error.message);
  } finally {
    computerThinking = false;
    render();
  }
}

function syncRoom(data) {
  room = data;

  if (data.fen) {
    game.load(data.fen);
  }

  selected = null;
  render();

  if (data.status === "finished") {
    stopPolling();
    notify("Партия завершена. Результат: " + (data.result || "не определён"));
  }
}

async function refreshRoom() {
  if (!room || mode !== "online") return;

  try {
    const data = await request(
      `/api/rooms/${room.id}?initData=${encodeURIComponent(initData)}`,
      "GET"
    );

    syncRoom(data);

    if (data.status === "playing") {
      $("gameTitle").textContent = "Онлайн-партия";
    }
  } catch (error) {
    console.error("Обновление комнаты:", error.message);
  }
}

function connectRoom() {
  closeConnection();

  if (!room) return;

  const protocol = location.protocol === "https:" ? "wss" : "ws";

  ws = new WebSocket(
    `${protocol}://${location.host}/ws/${room.id}`
  );

  ws.onopen = () => {
    $("connection").textContent = "● Онлайн";
    ws.send("sync");
  };

  ws.onmessage = () => {
    refreshRoom();
  };

  ws.onerror = () => {
    $("connection").textContent = "● Ошибка соединения";
  };

  ws.onclose = () => {
    $("connection").textContent = "● Переподключение";
  };

  // Резервное обновление состояния, если WebSocket отключился.
  pollTimer = setInterval(() => {
    if (mode === "online" && room) {
      refreshRoom();
    } else {
      stopPolling();
    }
  }, 2500);
}

$("computer").onclick = () => {
  closeConnection();
  game.reset();
  room = null;
  mode = "computer";
  flipped = false;
  computerThinking = false;
  showGame("Игра с компьютером");
};

$("create").onclick = async () => {
  try {
    closeConnection();

    const data = await request("/api/rooms");
    room = data;
    mode = "online";
    flipped = false;
    game.reset();

    showGame("Комната " + room.id);
    connectRoom();

    notify("Комната создана!\nКод приглашения: " + room.id);
  } catch (error) {
    notify(error.message);
  }
};

$("join").onclick = async () => {
  const code = $("roomCode").value.trim().toUpperCase();

  if (!code) {
    notify("Введи код комнаты.");
    return;
  }

  try {
    closeConnection();

    room = await request(
      `/api/rooms/${encodeURIComponent(code)}/join`
    );

    mode = "online";
    flipped = room.yourColor === "black";

    game.load(room.fen);
    showGame("Комната " + room.id);
    connectRoom();
  } catch (error) {
    notify(error.message);
  }
};

$("find").onclick = async () => {
  try {
    closeConnection();

    room = await request("/api/matchmake");
    mode = "online";
    flipped = room.yourColor === "black";

    game.load(room.fen);

    showGame(
      room.queued ? "Поиск соперника" : "Онлайн-партия"
    );

    connectRoom();

    if (room.queued) {
      notify("Ищем соперника. Не закрывай эту страницу.");
    }
  } catch (error) {
    notify(error.message);
  }
};

$("back").onclick = showHome;

$("flip").onclick = () => {
  flipped = !flipped;
  render();
};

$("undo").onclick = () => {
  if (mode === "online") {
    notify("Отмена ходов в онлайн-партии пока недоступна.");
    return;
  }

  if (computerThinking) return;

  game.undo();

  if (mode === "computer" && game.history().length) {
    game.undo();
  }

  selected = null;
  render();
};

$("restart").onclick = () => {
  if (mode === "online") {
    notify("Для новой онлайн-партии создай новую комнату.");
    return;
  }

  if (computerThinking) return;

  game.reset();
  selected = null;
  render();
};

$("resign").onclick = async () => {
  if (mode === "online" && room) {
    try {
      room = await request(
        `/api/rooms/${room.id}/resign`
      );

      syncRoom(room);
    } catch (error) {
      notify(error.message);
    }

    return;
  }

  if (confirm("Завершить текущую партию?")) {
    game.reset();
    selected = null;
    render();
  }
};

(async function initialize() {
  try {
    const data = await request("/api/auth");
    user = data.user;

    $("userLabel").textContent =
      user.first_name || "Игрок";

    $("connection").textContent = "● Подключено";
  } catch (error) {
    $("connection").textContent = "● Ошибка авторизации";
    console.error(error);
  }
})();
