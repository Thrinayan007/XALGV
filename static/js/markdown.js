/* Safe, zero-dependency Markdown renderer with ChatGPT-style code blocks and tables */

import { ICONS } from "./icons.js";

export function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function renderInline(rawText) {
  let s = escapeHtml(rawText);

  // Extract inline code first so formatting inside backticks is untouched
  const codeTokens = [];
  s = s.replace(/`([^`]+)`/g, (_, code) => {
    const token = `\x00IC${codeTokens.length}\x00`;
    codeTokens.push(`<code>${code}</code>`);
    return token;
  });

  // Markdown images ![alt](url) for external or /api/ artifact images
  s = s.replace(/!\[([^\]]*)\]\(((?:https?:\/\/|\/api\/)[^\s)]+)\)/g, (_, alt, url) => {
    return `<div class="md-image-wrap"><a href="${url}" target="_blank" rel="noopener noreferrer"><img class="md-image" src="${url}" alt="${alt}" loading="lazy" /></a></div>`;
  });

  // Markdown links [label](https://... or /api/...)
  s = s.replace(/\[([^\]]+)\]\(((?:https?:\/\/|\/api\/)[^\s)]+)\)/g, (_, label, url) => {
    return `<a href="${url}" target="_blank" rel="noopener noreferrer">${label}</a>`;
  });

  // Bold & italic
  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/__([^_]+)__/g, "<strong>$1</strong>");
  s = s.replace(/(^|[\s(])\*([^*]+)\*(?=[\s).,!?;:]|$)/g, "$1<em>$2</em>");
  s = s.replace(/~~([^~]+)~~/g, "<del>$1</del>");

  // Restore inline code
  s = s.replace(/\x00IC(\d+)\x00/g, (_, idx) => codeTokens[Number(idx)] || "");
  return s;
}

function parseTable(lines, startIdx) {
  const headerLine = lines[startIdx];
  const sepLine = lines[startIdx + 1];
  if (!headerLine || !sepLine || !headerLine.includes("|")) return null;
  if (!/^\s*\|?[\s:-]+\|[\s|:-]*$/.test(sepLine)) return null;

  const splitRow = (line) =>
    line
      .trim()
      .replace(/^\|/, "")
      .replace(/\|$/, "")
      .split("|")
      .map((c) => c.trim());

  const headers = splitRow(headerLine);
  const rows = [];
  let idx = startIdx + 2;
  while (idx < lines.length && lines[idx].includes("|") && lines[idx].trim() !== "") {
    rows.push(splitRow(lines[idx]));
    idx += 1;
  }

  let html = "<table><thead><tr>";
  for (const h of headers) html += `<th>${renderInline(h)}</th>`;
  html += "</tr></thead><tbody>";
  for (const r of rows) {
    html += "<tr>";
    for (let c = 0; c < headers.length; c++) {
      html += `<td>${renderInline(r[c] ?? "")}</td>`;
    }
    html += "</tr>";
  }
  html += "</tbody></table>";
  return { html, nextIdx: idx };
}

export function renderMarkdown(markdownText) {
  const src = String(markdownText ?? "").replace(/\r\n/g, "\n");
  if (!src.trim()) return "";

  // Extract fenced code blocks (supports unclosed blocks while streaming)
  const codeBlocks = [];
  const withPlaceholders = src.replace(/```([a-zA-Z0-9_+-]*)\n([\s\S]*?)(?:```|$)/g, (_, lang, code) => {
    const token = `\n\x00CB${codeBlocks.length}\x00\n`;
    const cleanLang = escapeHtml(lang || "text");
    const cleanCode = escapeHtml(code.replace(/\n$/, ""));
    codeBlocks.push(
      `<div class="code-block-wrap">` +
        `<div class="code-block-header">` +
          `<span>${cleanLang}</span>` +
          `<button class="code-copy-btn" data-copy-code="1">${ICONS.copy}<span>Copy code</span></button>` +
        `</div>` +
        `<pre><code>${cleanCode}</code></pre>` +
      `</div>`
    );
    return token;
  });

  const lines = withPlaceholders.split("\n");
  const out = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    if (!trimmed) {
      i += 1;
      continue;
    }

    const cbMatch = trimmed.match(/^\x00CB(\d+)\x00$/);
    if (cbMatch) {
      out.push(codeBlocks[Number(cbMatch[1])] || "");
      i += 1;
      continue;
    }

    // Horizontal rule
    if (/^(-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      out.push("<hr />");
      i += 1;
      continue;
    }

    // Headings
    const hMatch = line.match(/^(#{1,4})\s+(.+)$/);
    if (hMatch) {
      const level = hMatch[1].length;
      out.push(`<h${level}>${renderInline(hMatch[2])}</h${level}>`);
      i += 1;
      continue;
    }

    // Table
    const tbl = parseTable(lines, i);
    if (tbl) {
      out.push(tbl.html);
      i = tbl.nextIdx;
      continue;
    }

    // Blockquote
    if (trimmed.startsWith(">")) {
      const quoteLines = [];
      while (i < lines.length && lines[i].trim().startsWith(">")) {
        quoteLines.push(lines[i].trim().replace(/^>\s?/, ""));
        i += 1;
      }
      out.push(`<blockquote><p>${renderInline(quoteLines.join(" "))}</p></blockquote>`);
      continue;
    }

    // Unordered list
    if (/^\s*[-*•]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*[-*•]\s+/.test(lines[i])) {
        items.push(`<li>${renderInline(lines[i].replace(/^\s*[-*•]\s+/, ""))}</li>`);
        i += 1;
      }
      out.push(`<ul>${items.join("")}</ul>`);
      continue;
    }

    // Ordered list
    if (/^\s*\d+\.\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        items.push(`<li>${renderInline(lines[i].replace(/^\s*\d+\.\s+/, ""))}</li>`);
        i += 1;
      }
      out.push(`<ol>${items.join("")}</ol>`);
      continue;
    }

    // Paragraph
    const paraLines = [];
    while (
      i < lines.length &&
      lines[i].trim() !== "" &&
      !/^\x00CB\d+\x00$/.test(lines[i].trim()) &&
      !/^#{1,4}\s+/.test(lines[i]) &&
      !/^\s*[-*•]\s+/.test(lines[i]) &&
      !/^\s*\d+\.\s+/.test(lines[i]) &&
      !lines[i].trim().startsWith(">")
    ) {
      if (i + 1 < lines.length && lines[i].includes("|") && /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])) {
        break;
      }
      paraLines.push(lines[i]);
      i += 1;
    }
    if (paraLines.length) {
      out.push(`<p>${renderInline(paraLines.join("<br>"))}</p>`);
    }
  }

  return out.join("\n");
}
