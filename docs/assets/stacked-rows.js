// Marks up the wide tables on this site so that a phone can draw each row as a block of
// "column name, value" lines. extra.css does the drawing below 60em and ignores the marks above it.
//
// A table of MIN_COLUMNS columns or more is wide. One with three is wide when a cell holds a long
// path, which a phone would break every few letters. Any other fits a phone as a table.
// The marks are data attributes, never a class: Material styles `table:not([class])` only.

(function () {
  var MIN_COLUMNS = 4;
  var LONG_PATH = 20;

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

  function isWide(columns, longestCode) {
    return columns >= MIN_COLUMNS || (columns === 3 && longestCode > LONG_PATH);
  }

  function longestCode(table) {
    return Array.prototype.reduce.call(table.querySelectorAll("td code"), function (most, code) {
      return Math.max(most, code.textContent.length);
    }, 0);
  }

  function texts(row) {
    return Array.prototype.map.call(row.cells, function (cell) {
      return cell.textContent.trim();
    });
  }

  function run() {
    document.querySelectorAll(".md-typeset table:not([class])").forEach(function (table) {
      var headers = table.tHead && table.tHead.rows.length ? texts(table.tHead.rows[0]) : [];
      if (!isWide(headers.length, longestCode(table))) {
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
