// cm-chessboard wrapper: legal-move highlighting, last-move & check markers,
// hint arrows, promotion dialog. The board is a dumb view — all legality
// comes from the server state (DESIGN.md D6/D7).

import { Chessboard, COLOR, INPUT_EVENT_TYPE, FEN } from
  "../vendor/cm-chessboard/src/Chessboard.js";
import { Markers, MARKER_TYPE } from
  "../vendor/cm-chessboard/src/extensions/markers/Markers.js";
import { Arrows, ARROW_TYPE } from
  "../vendor/cm-chessboard/src/extensions/arrows/Arrows.js";
import { PromotionDialog } from
  "../vendor/cm-chessboard/src/extensions/promotion-dialog/PromotionDialog.js";

const ASSETS = "/vendor/cm-chessboard/assets/";

export function createBoard(containerId, { orientation = "white", onUserMove }) {
  const el = document.getElementById(containerId);
  el.innerHTML = ""; // a view may be re-entered: drop any previous board
  const board = new Chessboard(el, {
    position: FEN.start,
    orientation: orientation === "black" ? COLOR.black : COLOR.white,
    assetsUrl: ASSETS,
    extensions: [
      { class: Markers, props: {} },
      { class: Arrows, props: {} },
      { class: PromotionDialog, props: {} },
    ],
  });

  let legal = [];         // current legal uci list (server-provided)
  let inputColor = undefined; // COLOR.white/black/undefined(both)
  let inputOn = false;

  function pieceColorOn(square) {
    // piece char from the current position (board.state)
    const pieces = board.state.position.squares || {};
    const p = pieces[square];
    if (!p) return null;
    return p[0] === "w" ? COLOR.white : COLOR.black;
  }

  function setLegal(uciList, color /* "white"|"black"|null=both */) {
    legal = uciList || [];
    const want = color === "white" ? COLOR.white
      : color === "black" ? COLOR.black : undefined;
    if (want !== inputColor || !inputOn) {
      inputColor = want;
      if (!inputOn) {
        board.enableMoveInput(inputHandler, want);
        inputOn = true;
      } else {
        // re-register handler with the new color restriction
        board.disableMoveInput();
        board.enableMoveInput(inputHandler, want);
      }
    }
  }

  function disableInput() {
    if (inputOn) {
      board.disableMoveInput();
      inputOn = false;
    }
  }

  // NOTE: must be a *synchronous* function — cm-chessboard uses the boolean
  // return value (moveInputStarted/validateMoveInput) to accept/cancel the
  // drag. An async function would always return a truthy Promise.
  function inputHandler(event) {
    switch (event.type) {
      case INPUT_EVENT_TYPE.moveInputStarted: {
        board.removeMarkers();
        const from = event.squareFrom;
        const movesFrom = legal.filter((u) => u.slice(0, 2) === from);
        if (!movesFrom.length) return false;
        board.addMarker(MARKER_TYPE.frame, from);
        for (const u of movesFrom) board.addMarker(MARKER_TYPE.dot, u.slice(2, 4));
        return true;
      }
      case INPUT_EVENT_TYPE.movingOverSquare:
        return true;
      case INPUT_EVENT_TYPE.validateMoveInput: {
        const base = event.squareFrom + event.squareTo;
        const plain = legal.includes(base);
        const promos = legal.filter((u) => u.length === 5 && u.slice(0, 4) === base);
        if (promos.length) {
          // ask which piece, then submit the full uci ourselves
          const color = pieceColorOn(event.squareFrom) || COLOR.white;
          board.showPromotionDialog(event.squareTo, color, (res) => {
            if (res.type === "pieceSelected" && res.piece) {
              onUserMove(base + res.piece[1]);
            }
          });
          return false; // visual move canceled; server state will refresh
        }
        return plain;
      }
      case INPUT_EVENT_TYPE.moveInputFinished: {
        const base = event.squareFrom + event.squareTo;
        if (legal.includes(base)) onUserMove(base);
        return true;
      }
      default:
        return true;
    }
  }

  let posSyncTimer = null;

  function forceVisualSync() {
    // cm-chessboard drives even 0-duration animations through
    // requestAnimationFrame, which never fires when the tab is hidden —
    // so we periodically force the visual layer to match the state.
    try {
      board.view.redrawPieces(board.state.position.squares);
    } catch { /* ignore */ }
  }

  function setPosition(fen, animated = true) {
    board.setPosition(fen, animated).catch(() => {});
    clearTimeout(posSyncTimer);
    // let a real animation finish first (300ms default), then guarantee sync
    posSyncTimer = setTimeout(forceVisualSync, animated ? 400 : 30);
    return Promise.resolve();
  }

  function setOrientation(color) {
    const want = color === "black" ? COLOR.black : COLOR.white;
    if (board.state.orientation === want) return;
    // queue the animated turn (nice in visible tabs)…
    board.setOrientation(want, false).catch(() => {});
    // …and apply synchronously: the turn's visual+state update lives inside
    // a rAF callback, which never runs in hidden tabs (online play!).
    try {
      board.state.orientation = want;
      board.view.redrawBoard();
      board.view.redrawPieces(board.state.position.squares);
    } catch { /* ignore */ }
    clearTimeout(posSyncTimer);
    posSyncTimer = setTimeout(forceVisualSync, 30);
  }

  function markLastMove(lastUci, checkSquare) {
    board.removeMarkers();
    if (lastUci) {
      board.addMarker(MARKER_TYPE.frame, lastUci.slice(0, 2));
      board.addMarker(MARKER_TYPE.frame, lastUci.slice(2, 4));
    }
    if (checkSquare) board.addMarker(MARKER_TYPE.circleDanger, checkSquare);
  }

  function showHintArrow(uci) {
    board.removeArrows();
    if (uci && uci.length >= 4) {
      board.addArrow(ARROW_TYPE.warning, uci.slice(0, 2), uci.slice(2, 4));
    }
  }

  function clearArrows() {
    board.removeArrows();
  }

  // Analysis view: green = engine's better move, red = how the opponent punishes
  function showAnalysisArrows(bestUci, refutUci) {
    board.removeArrows();
    if (bestUci && bestUci.length >= 4) {
      board.addArrow(ARROW_TYPE.success, bestUci.slice(0, 2), bestUci.slice(2, 4));
    }
    if (refutUci && refutUci.length >= 4) {
      board.addArrow(ARROW_TYPE.danger, refutUci.slice(0, 2), refutUci.slice(2, 4));
    }
  }

  return {
    board,
    setPosition,
    setOrientation,
    setLegal,
    disableInput,
    markLastMove,
    showHintArrow,
    clearArrows,
    showAnalysisArrows,
  };
}
