"use client";

import React, { useState } from "react";
import { Check, Copy, ExternalLink } from "lucide-react";

type TableAlign = "left" | "center" | "right";

type MarkdownBlock =
  | { type: "heading"; level: 2 | 3 | 4; text: string }
  | { type: "hr" }
  | { type: "code"; lang: string; content: string }
  | { type: "blockquote"; text: string }
  | { type: "table"; headers: string[]; alignments: TableAlign[]; rows: string[][] }
  | { type: "ul_item"; text: string; nested: boolean }
  | { type: "ol_item"; ordinal: string; text: string }
  | { type: "paragraph"; text: string };

function isSafeHref(rawUrl: string): boolean {
  const url = rawUrl.trim();
  return (
    url.startsWith("https://") ||
    url.startsWith("http://") ||
    url.startsWith("/")
  );
}

function renderInline(text: string): React.ReactNode[] {
  const tokenRe =
    /(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\([^)\s]+\)|\*[^*\n]+\*)/g;
  const parts = text.split(tokenRe);

  return parts.map((part, idx) => {
    if (!part) return null;

    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      return (
        <strong key={idx} className="font-semibold text-white">
          {renderInline(part.slice(2, -2))}
        </strong>
      );
    }

    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
      return (
        <code
          key={idx}
          className="rounded-md border border-slate-700/70 bg-slate-800/90 px-1.5 py-0.5 font-mono text-[11px] text-sky-300"
        >
          {part.slice(1, -1)}
        </code>
      );
    }

    if (part.startsWith("[") && part.endsWith(")")) {
      const linkMatch = /^\[([^\]]+)\]\(([^)\s]+)\)$/.exec(part);
      if (linkMatch) {
        const [, label, href] = linkMatch;
        if (isSafeHref(href)) {
          const isExternal = href.startsWith("http://") || href.startsWith("https://");
          return (
            <a
              key={idx}
              href={href}
              target={isExternal ? "_blank" : undefined}
              rel={isExternal ? "noopener noreferrer" : undefined}
              className="inline-flex items-center gap-1 font-medium text-sky-400 underline decoration-sky-500/40 underline-offset-2 transition hover:text-sky-300 hover:decoration-sky-300"
            >
              <span>{label}</span>
              {isExternal && <ExternalLink className="inline h-3 w-3 opacity-75" />}
            </a>
          );
        }
        return <React.Fragment key={idx}>{label}</React.Fragment>;
      }
    }

    if (part.startsWith("*") && part.endsWith("*") && part.length > 2) {
      return (
        <em key={idx} className="italic text-slate-300">
          {part.slice(1, -1)}
        </em>
      );
    }

    return <React.Fragment key={idx}>{part}</React.Fragment>;
  });
}

function splitTableRow(line: string): string[] {
  const trimmed = line.trim().replace(/^\|/, "").replace(/\|$/, "");
  return trimmed.split("|").map((cell) => cell.trim());
}

function isTableSeparator(line: string): boolean {
  const trimmed = line.trim();
  if (!trimmed.includes("-")) return false;
  const cells = splitTableRow(trimmed);
  return cells.length > 0 && cells.every((c) => /^:?-{3,}:?$/.test(c));
}

function parseAlignments(line: string): TableAlign[] {
  return splitTableRow(line).map((cell) => {
    const starts = cell.startsWith(":");
    const ends = cell.endsWith(":");
    if (starts && ends) return "center";
    if (ends) return "right";
    return "left";
  });
}

function parseBlocks(markdown: string): MarkdownBlock[] {
  const rawLines = markdown.split(/\r?\n/);
  const blocks: MarkdownBlock[] = [];
  let i = 0;

  while (i < rawLines.length) {
    const line = rawLines[i];
    const trimmed = line.trim();

    if (!trimmed || trimmed.startsWith("![")) {
      i += 1;
      continue;
    }

    // Fenced code block
    if (trimmed.startsWith("```")) {
      const lang = trimmed.slice(3).trim();
      const codeLines: string[] = [];
      i += 1;
      while (i < rawLines.length && !rawLines[i].trim().startsWith("```")) {
        codeLines.push(rawLines[i]);
        i += 1;
      }
      if (i < rawLines.length) i += 1;
      blocks.push({ type: "code", lang, content: codeLines.join("\n") });
      continue;
    }

    // Horizontal rule
    if (/^(?:-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      blocks.push({ type: "hr" });
      i += 1;
      continue;
    }

    // Headings (####, ###, ##)
    if (trimmed.startsWith("#### ")) {
      blocks.push({ type: "heading", level: 4, text: trimmed.slice(5) });
      i += 1;
      continue;
    }
    if (trimmed.startsWith("### ")) {
      blocks.push({ type: "heading", level: 3, text: trimmed.slice(4) });
      i += 1;
      continue;
    }
    if (trimmed.startsWith("## ")) {
      blocks.push({ type: "heading", level: 2, text: trimmed.slice(3) });
      i += 1;
      continue;
    }

    // Markdown table (header row + separator row + body rows)
    if (
      trimmed.includes("|") &&
      i + 1 < rawLines.length &&
      isTableSeparator(rawLines[i + 1])
    ) {
      const headers = splitTableRow(trimmed);
      const alignments = parseAlignments(rawLines[i + 1]);
      const rows: string[][] = [];
      i += 2;
      while (
        i < rawLines.length &&
        rawLines[i].trim().includes("|") &&
        !rawLines[i].trim().startsWith("```")
      ) {
        rows.push(splitTableRow(rawLines[i]));
        i += 1;
      }
      blocks.push({ type: "table", headers, alignments, rows });
      continue;
    }

    // Blockquote
    if (trimmed.startsWith("> ")) {
      blocks.push({ type: "blockquote", text: trimmed.slice(2) });
      i += 1;
      continue;
    }

    // Unordered list item (- or *)
    if (/^\s*[-*]\s+/.test(line)) {
      const nested = /^\s{2,}[-*]\s+/.test(line);
      blocks.push({
        type: "ul_item",
        text: trimmed.replace(/^[-*]\s+/, ""),
        nested,
      });
      i += 1;
      continue;
    }

    // Ordered list item (1. ...)
    const olMatch = /^(\d+)\.\s+(.*)$/.exec(trimmed);
    if (olMatch) {
      blocks.push({ type: "ol_item", ordinal: olMatch[1], text: olMatch[2] });
      i += 1;
      continue;
    }

    // Standard paragraph
    blocks.push({ type: "paragraph", text: trimmed });
    i += 1;
  }

  return blocks;
}

function alignClass(align: TableAlign | undefined): string {
  if (align === "right") return "text-right";
  if (align === "center") return "text-center";
  return "text-left";
}

export function BriefingMarkdown({ markdown }: { markdown: string }) {
  const [copied, setCopied] = useState(false);
  const blocks = parseBlocks(markdown);

  function copyText() {
    navigator.clipboard?.writeText(markdown).catch(() => {});
    setCopied(true);
    setTimeout(() => setCopied(false), 1800);
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-end">
        <button
          type="button"
          onClick={copyText}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700/70 bg-slate-800/60 px-2.5 py-1 text-[11px] font-medium text-slate-300 transition hover:border-slate-600 hover:text-white"
        >
          {copied ? (
            <>
              <Check className="h-3 w-3 text-emerald-400"/>
              Copied
            </>
          ) : (
            <>
              <Copy className="h-3 w-3"/>
              Copy Markdown
            </>
          )}
        </button>
      </div>

      <div className="space-y-3 text-[13.5px] leading-relaxed text-slate-200">
        {blocks.map((block, idx) => {
          switch (block.type) {
            case "heading":
              if (block.level === 2) {
                return (
                  <h3
                    key={idx}
                    className="border-b border-slate-800/80 pb-2 pt-1 text-base font-semibold tracking-tight text-white"
                  >
                    {renderInline(block.text)}
                  </h3>
                );
              }
              if (block.level === 3) {
                return (
                  <h4
                    key={idx}
                    className="pt-2 text-sm font-semibold tracking-tight text-sky-200"
                  >
                    {renderInline(block.text)}
                  </h4>
                );
              }
              return (
                <h5
                  key={idx}
                  className="pt-1 text-xs font-semibold uppercase tracking-wider text-slate-300"
                >
                  {renderInline(block.text)}
                </h5>
              );

            case "hr":
              return <hr key={idx} className="my-2 border-slate-800/80" />;

            case "blockquote":
              return (
                <blockquote
                  key={idx}
                  className="rounded-r-xl border-l-2 border-sky-500/60 bg-slate-950/60 px-3.5 py-2 text-xs text-slate-300"
                >
                  {renderInline(block.text)}
                </blockquote>
              );

            case "code":
              return (
                <pre
                  key={idx}
                  className="overflow-x-auto rounded-xl border border-slate-800 bg-slate-950/90 p-3 font-mono text-[11.5px] text-sky-200"
                >
                  <code>{block.content}</code>
                </pre>
              );

            case "table":
              return (
                <div
                  key={idx}
                  className="overflow-x-auto rounded-xl border border-slate-800/90 bg-slate-950/70"
                >
                  <table className="w-full border-collapse text-xs">
                    <thead>
                      <tr className="border-b border-slate-800 bg-slate-900/90 text-[11px] font-semibold uppercase tracking-wider text-slate-300">
                        {block.headers.map((header, hIdx) => (
                          <th
                            key={hIdx}
                            className={`whitespace-nowrap px-3.5 py-2.5 ${alignClass(
                              block.alignments[hIdx]
                            )}`}
                          >
                            {renderInline(header)}
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-800/70">
                      {block.rows.map((row, rIdx) => (
                        <tr
                          key={rIdx}
                          className="transition hover:bg-slate-800/35"
                        >
                          {block.headers.map((_, cIdx) => (
                            <td
                              key={cIdx}
                              className={`whitespace-nowrap px-3.5 py-2 tabular-nums text-slate-200 ${alignClass(
                                block.alignments[cIdx]
                              )}`}
                            >
                              {renderInline(row[cIdx] ?? "")}
                            </td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              );

            case "ul_item":
              return (
                <div
                  key={idx}
                  className={`flex items-start gap-2.5 ${
                    block.nested
                      ? "ml-5 rounded-lg border border-slate-800/70 bg-slate-950/60 px-3 py-2 text-slate-300"
                      : ""
                  }`}
                >
                  <span className="mt-2 h-1.5 w-1.5 shrink-0 rounded-full bg-sky-400" />
                  <span className="min-w-0 flex-1">{renderInline(block.text)}</span>
                </div>
              );

            case "ol_item":
              return (
                <div key={idx} className="flex items-start gap-2.5">
                  <span className="mt-0.5 inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-md bg-slate-800 font-mono text-[11px] font-semibold text-sky-300">
                    {block.ordinal}
                  </span>
                  <span className="min-w-0 flex-1">{renderInline(block.text)}</span>
                </div>
              );

            case "paragraph":
              return <p key={idx}>{renderInline(block.text)}</p>;
          }
        })}
      </div>
    </div>
  );
}