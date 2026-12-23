// Marks up the wide tables on this site so that a phone can draw each row as a block of
// "column name, value" lines. extra.css does the drawing below 60em and ignores the marks above it.
//
// A table of MIN_COLUMNS columns or more is wide. One with fewer fits a phone as a table.
// The marks are data attributes, never a class: Material styles `table:not([class])` only.
//
// Everything above `run` is pure, and exported under node for
// scripts/tests/test_stacked_rows_js.py.

(function () {
  var MIN_COLUMNS = 4;

  // What each cell of a row carries: its column's name, and whether it holds nothing to read.
  // The first cell names the row, so it takes no label.
  function cellMarks(headers, cells) {
    return cells.map(function (text, c) {
      return {
        label: c === 0 ? "" : headers[c] || "",
        empty: text === "" || text === "\u2014" || text === "-",
      };
    });
  }

  function isWide(headers) {
    return headers.length >= MIN_COLUMNS;
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = { cellMarks: cellMarks, isWide: isWide };
  }
  if (typeof document === "undefined") {
    return;
  }

  function texts(row) {
    return Array.prototype.map.call(row.cells, function (cell) {
      return cell.textContent.trim();
    });
  }

  function run() {
    document.querySelectorAll(".md-typeset table:not([class])").forEach(function (table) {
      var headers = table.tHead && table.tHead.rows.length ? texts(table.tHead.rows[0]) : [];
      if (!isWide(headers)) {
        return;
      }
      table.setAttribute("data-stacked", "");
      Array.prototype.forEach.call(table.tBodies, function (body) {
        Array.prototype.forEach.call(body.rows, function (row) {
          cellMarks(headers, texts(row)).forEach(function (mark, c) {
            if (mark.label) {
              row.cells[c].setAttribute("data-label", mark.label);
            }
            row.cells[c].toggleAttribute("data-empty", mark.empty);
          });
        });
      });
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", run);
  } else {
    run();
  }
})();
