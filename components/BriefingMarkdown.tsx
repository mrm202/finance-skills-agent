"use client";

import React, { useState } from "react";
import { Check, Copy } from "lucide-react";

function renderInline(text: string): React.ReactNode[] {
  const parts = text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g);
  return parts.map((part, idx) => {
    if (part.startsWith("**") && part.endsWith("**")) {
      return (
        <strong key={idx} className="font-semibold text-white">
          {part.slice(2, -2)}
        </strong>
      );
    }
    if (part.startsWith("`") && part.endsWith("`")) {
      return (
        <code
          key={idx}
          className="rounded-md border border-slate-700/70 bg-slate-800/90 px-1.5 py-0.5 font-mono text-[11px] text-sky-300"
        >
          {part.slice(1, -1)}
        </code>
      );
    }
    return <React.Fragment key={idx}>{part}</React.Fragment>;
  });
}

export function BriefingMarkdown({ markdown }: { markdown: string }) {
  const [copied, setCopied] = useState(false);
  const lines = markdown
    .split(/\r?\n/)
    .filter((line) => line.trim() !== "" && !line.trim().startsWith("!["));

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
              <Check className="h-3 w-3 text-emerald-400" />
              Copied
            </>
          ) : (
            <>
              <Copy className="h-3 w-3" />
              Copy Markdown
            </>
          )}
        </button>
      </div>

      <div className="space-y-2.5 text-[13.5px] leading-relaxed text-slate-200">
        {lines.map((line, i) => {
          const trimmed = line.trim();
          if (trimmed.startsWith("## ")) {
            return (
              <h3
                key={i}
                className="border-b border-slate-800/80 pb-2 text-base font-semibold tracking-tight text-white"
              >
                {renderInline(trimmed.slice(3))}
              </h3>
            );
          }
          if (trimmed.startsWith("- ")) {
            const isNested = line.startsWith("  - ");
            return (
              <div
                key={i}
                className={`flex items-start gap-2.5 ${
                  isNested
                    ? "ml-5 rounded-lg border border-slate-800/70 bg-slate-950/60 px-3 py-2 text-slate-300"
                    : ""
                }`}
              >
                <span className="mt-2 h-1.5 w-1.5 shrink-0 rounded-full bg-sky-400" />
                <span className="min-w-0 flex-1">{renderInline(trimmed.slice(2))}</span>
              </div>
            );
          }
          return <p key={i}>{renderInline(trimmed)}</p>;
        })}
      </div>
    </div>
  );
}
