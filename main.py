#!/usr/bin/env python3
# blazie-flags: self-voice
"""
Slide Puzzle - a sliding tile puzzle for BTSpeak
================================================

The numbered tiles are mixed up on a square board with one blank space.
Slide tiles into the blank until they read 1, 2, 3 ... from the top left,
row by row, with the blank in the bottom right corner.

    dot 1   move up            dot 4   move down
    dot 3   move left          dot 6   move right
    space   slide the tile you are on into the blank
    dot 2   read the row you are on
    dot 5   read the column you are on
    dot 7   where am I: position, moves, tiles in place, where the blank is
    dot 8   pause menu: new puzzle, or quit to the start screen

A tile slides when it is in the same row or column as the blank. If there
are other tiles between it and the blank they slide along with it.

Keys are read raw from the BTSpeak keyboard server with exclusive access,
so single dots arrive as dots rather than being translated to letters.
Older BTSpeak versions have no keyboard server; there the keys come from
BRLTTY over BrlAPI instead.
"""

import json
import os
import queue
import random
import select
import threading
import time

from BTSpeak import host, kb_client as kb

SAVE_FILE = os.path.expanduser("~/.slide-puzzle.json")
SIZES = [3, 4, 5]

KEY_SPACE = 0x39
KEY_DOT1, KEY_DOT2, KEY_DOT3, KEY_DOT4, KEY_DOT5, KEY_DOT6, KEY_DOT7, KEY_DOT8 = range(0x1F1, 0x1F9)

# (row change, column change)
MOVES = {
    KEY_DOT1: (-1, 0),
    KEY_DOT4: (1, 0),
    KEY_DOT3: (0, -1),
    KEY_DOT6: (0, 1),
}


# ---------------------------------------------------------------------------
# Sound (optional: the game works silently if pygame or audio is missing)
# ---------------------------------------------------------------------------

class Sounds:
    RATE = 44100

    def __init__(self) -> None:
        self.ok = False
        try:
            os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
            import numpy as np
            import pygame
            pygame.mixer.pre_init(self.RATE, -16, 2, 512)
            pygame.mixer.init()
            pygame.mixer.set_num_channels(16)
        except Exception:
            return
        self.np = np
        self.pygame = pygame
        self.cache: dict = {}
        tone, noise = self._tone, self._noise
        self.bump = self._sound(tone(110, 0.09, "square", 0.6))
        self.slide = self._sound(noise(0.14, 0.05, smooth=30, vol=0.6) + tone(330, 0.14, "triangle", 0.3))
        self.home = self._sound(np.concatenate([tone(988, 0.05, "triangle", 0.5),
                                                tone(1319, 0.08, "triangle", 0.5)]))
        self.error = self._sound(tone(160, 0.25, "square", 0.5) + tone(168, 0.25, "square", 0.5))
        self.shuffle = self._sound(np.concatenate(
            [noise(0.06, 0.03, smooth=20, vol=0.5) for _ in range(6)]))
        self.win = self._sound(np.concatenate(
            [tone(f, 0.13) for f in (523, 659, 784, 1047)] + [tone(f, 0.11) for f in (784, 1047)]
            + [tone(1319, 0.5)]))
        self.ok = True

    def _env(self, n: int, attack: float = 0.004, release: float = 0.03):
        np = self.np
        env = np.ones(n)
        a = min(n, int(self.RATE * attack))
        r = min(n - a, int(self.RATE * release))
        if a:
            env[:a] = np.linspace(0, 1, a)
        if r:
            env[-r:] = np.linspace(1, 0, r)
        return env

    def _tone(self, freq: float, dur: float, shape: str = "sine", vol: float = 1.0):
        np = self.np
        t = np.arange(int(self.RATE * dur)) / self.RATE
        phase = 2 * np.pi * freq * t
        if shape == "square":
            wave = np.sign(np.sin(phase)) * 0.5
        elif shape == "triangle":
            wave = 2 / np.pi * np.arcsin(np.sin(phase))
        else:
            wave = (np.sin(phase) + 0.3 * np.sin(2 * phase)) / 1.3
        return wave * self._env(len(t)) * vol

    def _noise(self, dur: float, decay: float, smooth: int = 8, vol: float = 1.0):
        np = self.np
        n = int(self.RATE * dur)
        wave = np.convolve(np.random.uniform(-1, 1, n), np.ones(smooth) / smooth, "same")
        wave /= np.max(np.abs(wave))
        return wave * np.exp(-np.arange(n) / (self.RATE * decay)) * self._env(n) * vol

    def _sound(self, mono):
        np = self.np
        pcm = (np.clip(mono, -1, 1) * 32767 * 0.8).astype(np.int16)
        return self.pygame.sndarray.make_sound(np.column_stack((pcm, pcm)))

    def _pan(self, col: int, size: int) -> tuple[float, float]:
        import math
        angle = (col / (size - 1) if size > 1 else 0.5) * (math.pi / 2)
        return math.cos(angle), math.sin(angle)

    def _play(self, sound, col: int | None = None, size: int = 3, volume: float = 1.0) -> None:
        ch = self.pygame.mixer.find_channel(True)
        if col is None:
            ch.set_volume(volume, volume)
        else:
            left, right = self._pan(col, size)
            ch.set_volume(left * volume, right * volume)
        ch.play(sound)

    def step(self, row: int, col: int, size: int) -> None:
        """A tick placed left to right by column, higher pitched toward the top row."""
        if not self.ok:
            return
        key = (row, size)
        if key not in self.cache:
            freq = 1600 * (0.75 ** row)
            self.cache[key] = self._sound(self._tone(freq, 0.03, "triangle", 0.6))
        self._play(self.cache[key], col, size, 0.7)

    def play(self, name: str, col: int | None = None, size: int = 3) -> None:
        if self.ok:
            self._play(getattr(self, name), col, size)

    def close(self) -> None:
        if self.ok:
            self.pygame.mixer.quit()


# ---------------------------------------------------------------------------
# Keyboard (same approach as Sky Catch)
# ---------------------------------------------------------------------------

class Keys:
    """Reads key presses on a background thread, as KEY_* codes."""

    def __init__(self) -> None:
        self.events: queue.Queue[int] = queue.Queue()
        self.running = True
        self.conn = None
        self.brl = None
        self.held: set[int] = set()   # keys currently down (keyboard server only)
        if kb.server_available():
            self.conn = kb.connect(kb.FLAG_EXCLUSIVE | kb.FLAG_WANT_RAW)
            reader = self._read_server
        else:
            import brlapi
            self.brlapi = brlapi
            self.brl = brlapi.Connection()
            self.brl.enterTtyMode(current_vt())
            self.brl.acceptAllKeys()
            reader = self._read_brlapi
        self.thread = threading.Thread(target=reader, daemon=True)
        self.thread.start()

    def _read_server(self) -> None:
        while self.running:
            try:
                ev = self.conn.read_key(timeout=0.1)
                if ev.key is None:
                    continue
                self.conn.ack_consume()
                if ev.state:
                    self.held.add(ev.key)
                    self.events.put(ev.key)
                else:
                    self.held.discard(ev.key)
            except (EOFError, OSError):
                break

    def _read_brlapi(self) -> None:
        b = self.brlapi
        syms = {0xFF08: KEY_DOT7, 0xFF0D: KEY_DOT8}
        while self.running:
            try:
                if not select.select([self.brl.fileDescriptor], [], [], 0.1)[0]:
                    continue
                code = self.brl.readKey(False)
                if code is None:
                    continue
                e = self.brl.expandKeyCode(code)
            except (b.ConnectionError, b.OperationError, OSError):
                break
            if e["type"] == b.KEY_TYPE_CMD and e["command"] == b.KEY_CMD_PASSDOTS:
                dots = e["argument"]
                if dots == 0:
                    self.events.put(KEY_SPACE)
                elif dots & (dots - 1) == 0:
                    self.events.put(KEY_DOT1 + dots.bit_length() - 1)
            elif e["type"] == b.KEY_TYPE_SYM:
                key = syms.get(e["command"] | e["argument"])
                if key is not None:
                    self.events.put(key)

    def get(self, timeout: float | None = None) -> int | None:
        try:
            return self.events.get(timeout=timeout)
        except queue.Empty:
            return None

    def clear(self) -> None:
        while not self.events.empty():
            self.events.get_nowait()

    def close(self) -> None:
        # Hold on to the keyboard until every key is released. Otherwise the
        # release of the dot 8 that quit the game reaches BRLTTY, which treats
        # it as Enter, and the BTSpeak menu starts the game again.
        deadline = time.monotonic() + 3.0
        while self.held and self.thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.02)
        time.sleep(0.1)
        self.running = False
        self.thread.join(timeout=0.3)
        if self.conn:
            self.conn.close()
        else:
            self.brl.leaveTtyMode()
            self.brl.closeConnection()


def current_vt() -> int:
    try:
        with open("/sys/class/tty/tty0/active") as fh:
            return int(fh.read().strip().removeprefix("tty"))
    except (OSError, ValueError):
        return 1


def say(text: str) -> None:
    host.say(text, immediate=True)


# ---------------------------------------------------------------------------
# Puzzle
# ---------------------------------------------------------------------------

def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def duration(seconds: float) -> str:
    seconds = int(seconds)
    m, s = divmod(seconds, 60)
    if m:
        return f"{plural(m, 'minute')} {plural(s, 'second')}"
    return plural(s, "second")


class Board:
    def __init__(self, size: int) -> None:
        self.size = size
        self.tiles = list(range(1, size * size)) + [0]

    def at(self, row: int, col: int) -> int:
        return self.tiles[row * self.size + col]

    def blank(self) -> tuple[int, int]:
        return divmod(self.tiles.index(0), self.size)

    def home(self, tile: int) -> tuple[int, int]:
        return divmod(tile - 1, self.size)

    def in_place(self, row: int, col: int) -> bool:
        t = self.at(row, col)
        return t != 0 and self.home(t) == (row, col)

    def placed(self) -> int:
        return sum(1 for i, t in enumerate(self.tiles) if t and t == i + 1)

    def solved(self) -> bool:
        return self.placed() == self.size * self.size - 1

    def slide(self, row: int, col: int) -> list[int]:
        """Slides the tile at row, col (and any between it and the blank) toward
        the blank. Returns the tiles moved, nearest the blank first, or an empty
        list if the tile is not in line with the blank."""
        br, bc = self.blank()
        if (row, col) == (br, bc) or (row != br and col != bc):
            return []
        dr = (row > br) - (row < br)
        dc = (col > bc) - (col < bc)
        moved = []
        r, c = br, bc
        while (r, c) != (row, col):
            nr, nc = r + dr, c + dc
            t = self.at(nr, nc)
            self.tiles[r * self.size + c] = t
            self.tiles[nr * self.size + nc] = 0
            moved.append(t)
            r, c = nr, nc
        return moved

    def shuffle(self) -> None:
        """Random legal moves of the blank, so the puzzle is always solvable."""
        n = self.size
        while True:
            last = None
            for _ in range(30 * n * n):
                br, bc = self.blank()
                options = [(br + dr, bc + dc) for dr, dc in ((0, 1), (0, -1), (1, 0), (-1, 0))
                           if 0 <= br + dr < n and 0 <= bc + dc < n and (br + dr, bc + dc) != last]
                r, c = random.choice(options)
                last = (br, bc)
                self.slide(r, c)
            # put the blank back in the bottom right so every puzzle starts the same way
            br, bc = self.blank()
            if bc != n - 1:
                self.slide(br, n - 1)
            br, bc = self.blank()
            if br != n - 1:
                self.slide(n - 1, bc)
            if self.placed() <= (n * n - 1) // 3:
                return


def tile_name(t: int) -> str:
    return str(t) if t else "blank"


def where(row: int, col: int) -> str:
    return f"row {row + 1} column {col + 1}"


class Game:
    def __init__(self, size: int, keys: Keys, sounds: Sounds) -> None:
        self.size = size
        self.keys = keys
        self.snd = sounds
        self.board = Board(size)
        self.board.shuffle()
        self.row, self.col = self.board.blank()
        self.moves = 0
        self.started = time.monotonic()

    def status(self) -> str:
        b = self.board
        br, bc = b.blank()
        t = b.at(self.row, self.col)
        here = f"{where(self.row, self.col)}, {tile_name(t)}"
        if t:
            hr, hc = b.home(t)
            here += ", in place" if (hr, hc) == (self.row, self.col) else f", belongs at {where(hr, hc)}"
        text = f"{here}. {plural(self.moves, 'move')}. {b.placed()} of {self.size * self.size - 1} tiles in place."
        if t:
            text += f" Blank at {where(br, bc)}."
        return text

    def read_row(self) -> str:
        cells = [tile_name(self.board.at(self.row, c)) for c in range(self.size)]
        return f"Row {self.row + 1}: " + ", ".join(cells)

    def read_col(self) -> str:
        cells = [tile_name(self.board.at(r, self.col)) for r in range(self.size)]
        return f"Column {self.col + 1}: " + ", ".join(cells)

    def move_cursor(self, dr: int, dc: int) -> None:
        r, c = self.row + dr, self.col + dc
        if not (0 <= r < self.size and 0 <= c < self.size):
            self.snd.play("bump", self.col, self.size)
            say("edge")
            return
        self.row, self.col = r, c
        self.snd.step(r, c, self.size)
        say(tile_name(self.board.at(r, c)))

    def slide(self) -> None:
        b = self.board
        t = b.at(self.row, self.col)
        if t == 0:
            self.snd.play("error", self.col, self.size)
            say("This is the blank. Move to a tile in the same row or column.")
            return
        br, bc = b.blank()
        moved = b.slide(self.row, self.col)
        if not moved:
            self.snd.play("error", self.col, self.size)
            say(f"{t} can't slide. The blank is at {where(br, bc)}.")
            return
        self.moves += len(moved)
        direction = ("left" if bc < self.col else "right") if br == self.row else ("up" if br < self.row else "down")
        self.snd.play("slide", self.col, self.size)
        # the cursor stays put, which is now the blank
        if len(moved) == 1:
            text = f"{t} {direction}"
        else:
            text = f"{', '.join(map(str, reversed(moved)))} {direction}"
        landed_home = [m for m in moved if b.tiles.index(m) == m - 1]
        if landed_home:
            self.snd.play("home")
            text += ", " + ", ".join(map(str, landed_home)) + " in place"
        say(text)

    def pause(self) -> str:
        """Returns 'resume', 'new' or 'quit'."""
        paused_at = time.monotonic()
        say("Paused. Space to keep playing, dot 1 for a new puzzle, dot 2 to read the whole board, "
            "dot 8 to quit to the start screen.")
        while True:
            key = self.keys.get()
            if key == KEY_SPACE:
                self.started += time.monotonic() - paused_at
                say("Playing. " + tile_name(self.board.at(self.row, self.col)))
                return "resume"
            if key == KEY_DOT1:
                return "new"
            if key == KEY_DOT8:
                return "quit"
            if key == KEY_DOT2:
                rows = []
                for r in range(self.size):
                    rows.append(f"Row {r + 1}: " + ", ".join(
                        tile_name(self.board.at(r, c)) for c in range(self.size)))
                say(". ".join(rows))

    def run(self) -> str:
        """Plays until solved or left. Returns 'solved', 'new' or 'quit'."""
        self.keys.clear()
        while True:
            key = self.keys.get()
            if key in MOVES:
                self.move_cursor(*MOVES[key])
            elif key == KEY_SPACE:
                self.slide()
                if self.board.solved():
                    return "solved"
            elif key == KEY_DOT2:
                say(self.read_row())
            elif key == KEY_DOT5:
                say(self.read_col())
            elif key == KEY_DOT7:
                say(self.status())
            elif key == KEY_DOT8:
                result = self.pause()
                if result != "resume":
                    return result


# ---------------------------------------------------------------------------
# Start screen
# ---------------------------------------------------------------------------

def load_save() -> dict:
    try:
        with open(SAVE_FILE) as fh:
            data = json.load(fh)
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def store_save(data: dict) -> None:
    try:
        with open(SAVE_FILE, "w") as fh:
            json.dump(data, fh)
    except OSError:
        pass


def size_name(n: int) -> str:
    return f"{n} by {n}, {n * n - 1} tiles"


def main() -> None:
    sounds = Sounds()
    try:
        keys = Keys()
    except Exception as exc:
        say(f"Could not get the keyboard: {exc}")
        return

    save = load_save()
    size = save.get("size", 3) if save.get("size") in SIZES else 3
    menu = "Dots 3 and 6 change the size, space to start, dot 7 for help, dot 8 to quit."
    help_text = ("Slide the tiles until they read 1, 2, 3 and so on from the top left, row by row, "
                 "with the blank in the bottom right corner. "
                 "Dot 1 moves up, dot 4 down, dot 3 left, dot 6 right. "
                 "Space slides the tile you are on into the blank. It must be in the same row or column "
                 "as the blank; tiles in between slide with it. After a slide you are on the blank. "
                 "Dot 2 reads your row, dot 5 your column, dot 7 says where you are and how you are doing. "
                 "Dot 8 pauses, for a new puzzle or to quit.")
    try:
        say(f"Slide Puzzle. Size {size_name(size)}. {menu}")
        while True:
            key = keys.get()
            if key == KEY_DOT8:
                break
            if key in (KEY_DOT3, KEY_DOT6):
                i = SIZES.index(size) + (1 if key == KEY_DOT6 else -1)
                if 0 <= i < len(SIZES):
                    size = SIZES[i]
                    sounds.play("slide")
                    best = save.get(f"best{size}")
                    say(size_name(size) + (f". Best {plural(best, 'move')}." if best else ""))
                else:
                    sounds.play("bump")
                    say(size_name(size))
                continue
            if key == KEY_DOT7:
                say(help_text + " " + menu)
                continue
            if key != KEY_SPACE:
                continue

            save["size"] = size
            store_save(save)
            while True:
                sounds.play("shuffle")
                game = Game(size, keys, sounds)
                say(f"Shuffled. {game.board.placed()} tiles in place. You are on the blank, "
                    f"in the bottom right corner.")
                result = game.run()
                if result != "new":
                    break
            if result == "solved":
                elapsed = time.monotonic() - game.started
                time.sleep(0.3)
                sounds.play("win")
                time.sleep(1.4)
                msg = f"Solved in {plural(game.moves, 'move')}, {duration(elapsed)}."
                best = save.get(f"best{size}")
                if not best or game.moves < best:
                    save[f"best{size}"] = game.moves
                    store_save(save)
                    if best:
                        msg += " New best!"
                else:
                    msg += f" Best {plural(best, 'move')}."
                say(msg + " " + menu)
            else:
                say(f"Size {size_name(size)}. {menu}")
            keys.clear()
    finally:
        keys.close()
        sounds.close()
        say("Goodbye")


if __name__ == "__main__":
    main()
