import "./globals.css";
import type { ReactNode } from "react";

export const metadata = { title: "ProcureAI", icons: { icon: "/precureai-mark.png" }, description: "Vendors make claims. We check the record." };

export default function RootLayout({ children }: { children: ReactNode }) {
  return (<html lang="en"><body>{children}</body></html>);
}
