import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "BoardVerse AI — Educational Video-to-Notes Studio",
  description:
    "Convert whiteboard lecture videos into structured, chronological, downloadable PDF notes with confidence review.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" className="dark h-full antialiased">
      <body className="min-h-full flex flex-col bg-[#060914] text-slate-100 selection:bg-violet-500/30 selection:text-white">
        {children}
      </body>
    </html>
  );
}
