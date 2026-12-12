import type { Metadata } from "next";
import "@fontsource-variable/golos-text";
import "@fontsource/ibm-plex-mono/400.css";
import "@/styles/base.css";
import "@/styles/registry.css";
import "@/styles/cards.css";
import "@/styles/review.css";
import { Workspace } from "@/components/workspace";

export const metadata: Metadata = {
  title: "ТехКонтроль · Проверки",
  robots: { index: false, follow: false },
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="ru">
      <body><Workspace>{children}</Workspace></body>
    </html>
  );
}
