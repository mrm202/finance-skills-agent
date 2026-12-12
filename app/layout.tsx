import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "FinOps Boundary AI | Build at Damco",
  description:
    "Boundary-enforced Enterprise Finance AI with SHA-256 pinned Agent Skills, LangGraph parallel Send subgraphs, sqlglot AST validation, declarative Plotly, and SSRF-safe asset proxying.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className="dark">
      <body className="min-h-screen bg-[#070B12] text-slate-100 antialiased selection:bg-sky-500/30">
        {children}
      </body>
    </html>
  );
}
