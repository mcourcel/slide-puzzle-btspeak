# Slide Puzzle

Numbered tiles are mixed up on a square board with one blank space. Slide them
until they read 1, 2, 3 and so on from the top left, row by row, with the blank
in the bottom right corner.

## Start screen

- dots 3 and 6: choose the size, 3 by 3, 4 by 4 or 5 by 5
- space: shuffle and start
- dot 7: help
- dot 8: quit

## Playing

- dot 1: move up, dot 4: move down
- dot 3: move left, dot 6: move right
- space: slide the tile you are on into the blank. It has to be in the same row
  or column as the blank; any tiles in between slide along with it. Afterwards
  you are on the blank.
- dot 2: read your row
- dot 5: read your column
- dot 7: where you are, what tile is there and where it belongs, moves so far,
  tiles in place, and where the blank is
- dot 8: pause. Space resumes, dot 1 gives a new puzzle, dot 2 reads the whole
  board, dot 8 quits to the start screen.

Each move ticks: higher for the top rows, lower for the bottom, and left or
right in stereo for the column. A chime means a tile just landed in its place.
The fewest moves for each size are remembered.

## Installing

Copy this folder onto the BTSpeak as `~/BTSpeak/bt-code/Projects/slide-puzzle`, then
start it from the Projects menu. It needs numpy and pygame, which the BTSpeak has.

There is also a Windows version that works with JAWS, NVDA and other screen readers:
https://github.com/mcourcel/slide-puzzle-windows

MIT licensed - see LICENSE.
