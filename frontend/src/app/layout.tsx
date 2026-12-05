import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Echo | Organizational Memory",
  description: "Remember why decisions were made.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}

